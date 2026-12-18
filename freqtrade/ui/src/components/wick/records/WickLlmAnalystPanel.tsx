import { useEffect, useRef, useState } from 'react';
import { Alert, Badge, Box, Button, Divider, Group, Stack, Text, TextInput } from '@mantine/core';
import { useTranslation } from 'react-i18next';
import { isAbortError } from '@/components/llm/formatters';
import { wickApi } from '@/core/api/wickApi';
import type { WickLlmAnalysis } from '@/core/api/wickTypes';
import { formatTs } from './recordsFormat';

function downloadJson(obj: unknown, filename: string): void {
  const url = URL.createObjectURL(
    new Blob([JSON.stringify(obj, null, 2)], { type: 'application/json' }),
  );
  const a = document.createElement('a');
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(url);
}

export interface WickLlmAnalystPanelProps {
  botId: string;
  symbols: string[];
  hours?: number;
  minZ: number;
  minDd: number;
  externalAnalyses: WickLlmAnalysis[];
}

export function WickLlmAnalystPanel({
  botId,
  symbols,
  hours,
  minZ,
  minDd,
  externalAnalyses,
}: WickLlmAnalystPanelProps) {
  const { t } = useTranslation('wick');
  const [question, setQuestion] = useState('');
  const [running, setRunning] = useState(false);
  const [exporting, setExporting] = useState(false);
  const [copied, setCopied] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [active, setActive] = useState<WickLlmAnalysis | null>(null);
  const [saved, setSaved] = useState<WickLlmAnalysis[]>([]);

  /** One controller per action: a new run aborts the previous one, unmount aborts all. */
  const batchRef = useRef<AbortController | null>(null);
  const bundleRef = useRef<AbortController | null>(null);
  const copiedTimer = useRef<ReturnType<typeof setTimeout> | null>(null);

  useEffect(
    () => () => {
      batchRef.current?.abort();
      bundleRef.current?.abort();
      if (copiedTimer.current !== null) clearTimeout(copiedTimer.current);
    },
    [],
  );

  useEffect(() => {
    if (typeof wickApi.listHistoryAnalyses !== 'function') return undefined;
    const controller = new AbortController();
    wickApi
      .listHistoryAnalyses(botId, 10, { signal: controller.signal })
      .then((res) => {
        if (!controller.signal.aborted) setSaved(res.items ?? []);
      })
      .catch(() => {
        /* non-blocking history load */
      });
    return () => controller.abort();
  }, [botId]);

  const allSaved = [...externalAnalyses, ...saved].filter(
    (item, idx, arr) => arr.findIndex((x) => x.analysis_id === item.analysis_id) === idx,
  );
  const displayed = active ?? allSaved[0] ?? null;

  const runBatch = async () => {
    batchRef.current?.abort();
    const controller = new AbortController();
    batchRef.current = controller;
    const { signal } = controller;
    setRunning(true);
    setError(null);
    try {
      const res = await wickApi.analyzeHistory(
        botId,
        {
          scope: 'batch',
          symbol: symbols.length > 0 ? symbols : undefined,
          ...(hours !== undefined && hours !== 24 ? { hours } : {}),
          min_z: minZ,
          min_dd: minDd,
          question,
        },
        { signal },
      );
      if (signal.aborted) return;
      setActive(res);
      setSaved((prev) => [res, ...prev]);
    } catch (err) {
      if (signal.aborted || isAbortError(err)) return;
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      if (batchRef.current === controller) {
        batchRef.current = null;
        setRunning(false);
      }
    }
  };

  const runBundle = async (mode: 'json' | 'markdown') => {
    bundleRef.current?.abort();
    const controller = new AbortController();
    bundleRef.current = controller;
    const { signal } = controller;
    setExporting(true);
    setError(null);
    try {
      const res = await wickApi.getHistoryLlmBundle(
        botId,
        {
          scope: 'batch',
          symbol: symbols.length > 0 ? symbols : undefined,
          ...(hours !== undefined && hours !== 24 ? { hours } : {}),
          min_z: minZ,
          min_dd: minDd,
          question,
        },
        { signal },
      );
      if (signal.aborted) return;
      if (mode === 'json') {
        downloadJson(res.json_bundle, `wick-llm-bundle-${Date.now()}.json`);
      } else {
        await navigator.clipboard?.writeText(res.markdown_dossier);
        setCopied(true);
        if (copiedTimer.current !== null) clearTimeout(copiedTimer.current);
        copiedTimer.current = setTimeout(() => setCopied(false), 2500);
      }
    } catch (err) {
      if (signal.aborted || isAbortError(err)) return;
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      if (bundleRef.current === controller) {
        bundleRef.current = null;
        setExporting(false);
      }
    }
  };

  return (
    <Box data-testid="wick-llm-analyst">
      <Stack gap="sm">
        <div>
          <Text size="sm" fw={700}>
            {t('records.llm.title')}
          </Text>
          <Text size="xs" c="dimmed">
            {t('records.llm.subtitle')}
          </Text>
        </div>

        <Group gap="xs" align="flex-end" wrap="wrap">
          <TextInput
            style={{ flex: 1, minWidth: 240 }}
            size="xs"
            value={question}
            onChange={(e) => setQuestion(e.currentTarget.value)}
            placeholder={t('records.llm.questionPlaceholder')}
          />
          <Button size="xs" loading={running} onClick={runBatch} data-testid="wick-llm-run-btn">
            {running ? t('records.llm.running') : t('records.llm.runBatch')}
          </Button>
          <Button
            size="xs"
            variant="default"
            loading={exporting}
            onClick={() => runBundle('json')}
          >
            {t('records.llm.exportJson')}
          </Button>
          <Button
            size="xs"
            variant="default"
            loading={exporting}
            onClick={() => runBundle('markdown')}
          >
            {copied ? t('records.llm.copied') : t('records.llm.copyMarkdown')}
          </Button>
        </Group>

        {error ? (
          <Alert color="red" role="alert">
            {t('records.llm.failed')}: {error}
          </Alert>
        ) : null}

        {displayed ? (
          <Box
            p="sm"
            data-testid="wick-llm-result"
            style={{
              borderLeft: '3px solid var(--mantine-color-violet-5)',
              background: 'var(--mantine-color-default)',
              borderRadius: 4,
            }}
          >
            <Stack gap={6}>
              <Group justify="space-between" wrap="wrap" gap="xs">
                <Text size="xs" c="dimmed">
                  {t('records.llm.meta', {
                    model: displayed.model,
                    ms: displayed.latency_ms ?? 0,
                    count: displayed.wick_count ?? 0,
                  })}
                </Text>
                <Text size="xs" c="dimmed">
                  {formatTs(displayed.ts_ms)}
                </Text>
              </Group>
              <div>
                <Text size="xs" c="dimmed">
                  {t('records.llm.headline')}
                </Text>
                <Text size="sm" fw={700}>
                  {displayed.headline}
                </Text>
              </div>
              {displayed.regime_audit ? (
                <div>
                  <Text size="xs" c="dimmed">
                    {t('records.llm.regimeAudit')}
                  </Text>
                  <Text size="sm" lh={1.55}>
                    {displayed.regime_audit}
                  </Text>
                </div>
              ) : null}
              {displayed.risk_warnings.length > 0 ? (
                <div>
                  <Text size="xs" c="dimmed">
                    {t('records.llm.riskWarnings')}
                  </Text>
                  <Stack gap={2} component="ul" m={0} pl="md">
                    {displayed.risk_warnings.map((w, idx) => (
                      <li key={idx}>
                        <Text size="sm">{w}</Text>
                      </li>
                    ))}
                  </Stack>
                </div>
              ) : null}
              {displayed.parameter_suggestions.length > 0 ? (
                <div>
                  <Text size="xs" c="dimmed">
                    {t('records.llm.suggestions')}
                  </Text>
                  <Stack gap={2} component="ul" m={0} pl="md">
                    {displayed.parameter_suggestions.map((s, idx) => (
                      <li key={idx}>
                        <Text size="sm">{s}</Text>
                      </li>
                    ))}
                  </Stack>
                </div>
              ) : null}
              {displayed.beginner_takeaway ? (
                <Text size="sm" c="teal" lh={1.55}>
                  {t('records.llm.beginnerTakeaway')}: {displayed.beginner_takeaway}
                </Text>
              ) : null}
            </Stack>
          </Box>
        ) : null}

        {allSaved.length > 1 ? (
          <>
            <Divider />
            <Group gap={6} wrap="wrap">
              <Text size="xs" c="dimmed">
                {t('records.llm.savedTitle')}:
              </Text>
              {allSaved.slice(0, 6).map((item) => (
                <Badge
                  key={item.analysis_id}
                  size="xs"
                  variant={displayed?.analysis_id === item.analysis_id ? 'filled' : 'light'}
                  color="violet"
                  component="button"
                  type="button"
                  style={{ cursor: 'pointer' }}
                  onClick={() => setActive(item)}
                >
                  {formatTs(item.ts_ms)} · {item.headline.slice(0, 18)}
                </Badge>
              ))}
            </Group>
          </>
        ) : null}
      </Stack>
    </Box>
  );
}
