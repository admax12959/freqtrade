import { useCallback, useEffect, useMemo, useState } from 'react';
import { CodeHighlight } from '@mantine/code-highlight';
import {
  ActionIcon,
  Alert,
  Badge,
  Button,
  Card,
  Code,
  CopyButton,
  Divider,
  Drawer,
  Grid,
  Group,
  MultiSelect,
  NumberInput,
  ScrollArea,
  Select,
  SimpleGrid,
  Skeleton,
  Stack,
  Switch,
  Table,
  Text,
  Textarea,
  TextInput,
  Title,
  Tooltip,
} from '@mantine/core';
import { useForm } from '@mantine/form';
import { notifications } from '@mantine/notifications';
import {
  IconAlertTriangle,
  IconArrowsExchange,
  IconCheck,
  IconCopy,
  IconEye,
  IconFileDiff,
  IconGitCompare,
  IconPlayerPlay,
  IconPlus,
  IconRefresh,
  IconSparkles,
} from '@tabler/icons-react';
import { useTranslation } from 'react-i18next';
import { llmApi } from '@/core/api/llmApi';
import { runOptimisticEntityMutation } from '@/core/api/optimistic';
import { useProbeBusy } from '@/core/api/probeGate';
import {
  ALLOWED_PROMPT_VARS,
  type AuditLogItemOut,
  type PromptDiffOut,
  type PromptPreviewResponse,
  type PromptVersionOut,
  type ProviderOut,
} from '@/core/api/types';
import { resourceCoordinator } from '@/core/state/epochResource';
import { formatNullableMs } from '@/core/state/selectors';
import { useDelayedBusy } from '@/core/timing/useDelayedBusy';
import { useBotStore } from '@/store/botStore';
import { useLlmStore } from '@/store/llmStore';
import {
  errorBadgeColor,
  extractApiError,
  formatUtcTimestamp,
  isAbortError,
  shortHash,
} from '@/components/llm/formatters';

interface PromptFormValues {
  profile: string;
  version: string;
  system_template: string;
  user_template: string;
  required_vars: string[];
  temperature: number;
  max_tokens: number;
  allow_thinking: boolean;
}

const DEFAULT_PROMPT_FORM: PromptFormValues = {
  profile: 'default',
  version: '',
  system_template:
    'You are a disciplined quantitative crypto trader. Return strict JSON with keys: action (hold|long|short|exit), confidence (0..1), risk_scale (0..1), reason (<=280 chars).',
  user_template:
    'Pair: {{ pair }} ({{ timeframe }})\nClose: {{ close }} | RSI: {{ rsi }} | EMA Fast/Slow: {{ ema_fast }}/{{ ema_slow }}\nCandidate: {{ candidate_side }}\nMarket Note: {{ market_note }}',
  required_vars: ['pair', 'timeframe', 'close'],
  temperature: 0.1,
  max_tokens: 512,
  allow_thinking: false,
};

const EMPTY_PROMPTS: PromptVersionOut[] = [];
const EMPTY_PROVIDERS: ProviderOut[] = [];

const ALLOWED_VAR_OPTIONS = ALLOWED_PROMPT_VARS.map((v) => ({ value: v, label: v }));

export function LlmPromptsPage() {
  const { t } = useTranslation('llm');
  const activeBotId = useBotStore((s) => s.activeBotId);
  const prompts = useLlmStore(
    (s) => (activeBotId ? s.byBot[activeBotId]?.prompts : undefined) ?? EMPTY_PROMPTS,
  );
  const providers = useLlmStore(
    (s) => (activeBotId ? s.byBot[activeBotId]?.providers : undefined) ?? EMPTY_PROVIDERS,
  );
  const fetchPrompts = useLlmStore((s) => s.fetchPrompts);
  const fetchProviders = useLlmStore((s) => s.fetchProviders);
  const fetchStatus = useLlmStore((s) => s.fetchStatus);
  const setPromptActiveLocal = useLlmStore((s) => s.setPromptActiveLocal);

  const probeBusy = useProbeBusy(activeBotId);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);

  // Diff drawer state
  const [diffOpened, setDiffOpened] = useState(false);
  const [diffFromId, setDiffFromId] = useState<string | null>(null);
  const [diffAgainstId, setDiffAgainstId] = useState<string | null>(null);
  const [diffData, setDiffData] = useState<PromptDiffOut | null>(null);
  const [diffLoading, setDiffLoading] = useState(false);
  const [diffError, setDiffError] = useState<string | null>(null);

  // Preview & Dry-Run drawer state
  const [previewOpened, setPreviewOpened] = useState(false);
  const [previewDraft, setPreviewDraft] = useState<{
    system_template: string;
    user_template: string;
    required_vars: string[];
  }>({
    system_template: DEFAULT_PROMPT_FORM.system_template,
    user_template: DEFAULT_PROMPT_FORM.user_template,
    required_vars: [...DEFAULT_PROMPT_FORM.required_vars],
  });
  const [sourceTraceId, setSourceTraceId] = useState('');
  const [previewProviderId, setPreviewProviderId] = useState<string | null>(null);
  const [recentTraces, setRecentTraces] = useState<AuditLogItemOut[]>([]);
  const [previewResult, setPreviewResult] = useState<PromptPreviewResponse | null>(null);
  const [previewLoading, setPreviewLoading] = useState(false);
  const [previewAiRunning, setPreviewAiRunning] = useState(false);
  const [previewError, setPreviewError] = useState<string | null>(null);

  const showSkeleton = useDelayedBusy(loading && prompts.length === 0);

  const form = useForm<PromptFormValues>({
    initialValues: DEFAULT_PROMPT_FORM,
    validate: {
      profile: (v) => (v.trim() ? null : t('prompts.form.validationRequired')),
      system_template: (v) => (v.trim() ? null : t('prompts.form.validationRequired')),
      user_template: (v) => (v.trim() ? null : t('prompts.form.validationRequired')),
    },
  });

  const loadData = useCallback(async () => {
    if (!activeBotId) {
      return;
    }
    setLoading(true);
    setError(null);
    try {
      await Promise.all([fetchPrompts(activeBotId), fetchProviders(activeBotId)]);
    } catch (err) {
      if (!isAbortError(err)) {
        setError(extractApiError(err, t('common.unknownError')));
      }
    } finally {
      setLoading(false);
    }
  }, [activeBotId, fetchPrompts, fetchProviders, t]);

  useEffect(() => {
    void loadData();
  }, [loadData]);

  // Fetch diff whenever Diff Drawer is open and both IDs are selected
  useEffect(() => {
    if (!diffOpened || !activeBotId || !diffFromId || !diffAgainstId) {
      setDiffData(null);
      setDiffError(null);
      return;
    }
    const resourceKey = `llm-prompt-diff:${activeBotId}`;
    let active = true;
    setDiffLoading(true);
    setDiffError(null);

    void resourceCoordinator
      .run(
        resourceKey,
        activeBotId,
        (signal) => llmApi.diffPrompts(activeBotId, diffFromId, diffAgainstId, { signal }),
        (data) => {
          if (active) {
            setDiffData(data);
          }
        },
      )
      .catch((err) => {
        if (!active || isAbortError(err)) {
          return;
        }
        setDiffError(extractApiError(err, t('common.unknownError')));
      })
      .finally(() => {
        if (active) {
          setDiffLoading(false);
        }
      });

    return () => {
      active = false;
      resourceCoordinator.abort(resourceKey);
    };
  }, [diffOpened, activeBotId, diffFromId, diffAgainstId, t]);

  // Fetch recent traces when Preview Drawer opens
  useEffect(() => {
    if (!previewOpened || !activeBotId) {
      return;
    }
    const resourceKey = `llm-preview-traces:${activeBotId}`;
    let active = true;
    void resourceCoordinator
      .run(
        resourceKey,
        activeBotId,
        (signal) => llmApi.listLogs(activeBotId, { limit: 15, offset: 0 }, { signal }),
        (data) => {
          if (active) {
            setRecentTraces(data.items);
          }
        },
      )
      .catch(() => {
        // Non-blocking convenience lookup
      });

    return () => {
      active = false;
      resourceCoordinator.abort(resourceKey);
    };
  }, [previewOpened, activeBotId]);

  const promptSelectOptions = useMemo(
    () =>
      prompts.map((p) => ({
        value: p.id,
        label: `${p.profile}@${p.version} (${shortHash(p.prompt_hash, 8)})${p.is_active ? ' ★' : ''}`,
      })),
    [prompts],
  );

  const providerSelectOptions = useMemo(
    () =>
      providers.map((p) => ({
        value: p.id,
        label: `${p.name} — ${p.model}${p.is_active ? ' ★' : ''}`,
      })),
    [providers],
  );

  const recentTraceOptions = useMemo(
    () =>
      recentTraces.map((item) => ({
        value: item.trace_id,
        label: `${item.pair} · ${item.action.toUpperCase()} · ${formatUtcTimestamp(item.ts_utc)} (${shortHash(item.trace_id, 8)})`,
      })),
    [recentTraces],
  );

  const handleInsertVar = (varName: string) => {
    const token = `{{ ${varName} }}`;
    const cur = form.values.user_template;
    form.setFieldValue(
      'user_template',
      cur ? `${cur}${cur.endsWith(' ') || cur.endsWith('\n') ? '' : ' '}${token}` : token,
    );
  };

  const handleLoadIntoEditor = (prompt: PromptVersionOut) => {
    form.setValues({
      profile: prompt.profile,
      version: '',
      system_template: prompt.system_template,
      user_template: prompt.user_template,
      required_vars: [...prompt.required_vars],
      temperature: prompt.temperature,
      max_tokens: prompt.max_tokens,
      allow_thinking: prompt.allow_thinking,
    });
  };

  const handleOpenDiff = (prompt?: PromptVersionOut) => {
    const activePrompt = prompts.find((p) => p.is_active);
    const primary = prompt?.id ?? activePrompt?.id ?? prompts[0]?.id ?? null;
    const secondary =
      prompts.find((p) => p.id !== primary)?.id ?? primary;
    setDiffFromId(primary);
    setDiffAgainstId(secondary);
    setDiffOpened(true);
  };

  const handleOpenPreview = (draft: {
    system_template: string;
    user_template: string;
    required_vars: string[];
  }) => {
    setPreviewDraft(draft);
    setPreviewResult(null);
    setPreviewError(null);
    setPreviewOpened(true);
  };

  const handleActivatePrompt = async (prompt: PromptVersionOut) => {
    if (!activeBotId || prompt.is_active) {
      return;
    }
    const prevActiveId = prompts.find((p) => p.is_active)?.id ?? null;

    await runOptimisticEntityMutation({
      entityKey: `llm-prompt-activate:${activeBotId}`,
      applyOptimistic: () => {
        setPromptActiveLocal(activeBotId, prompt.id, true);
      },
      rollbackEntity: () => {
        if (prevActiveId) {
          setPromptActiveLocal(activeBotId, prevActiveId, true);
        } else {
          setPromptActiveLocal(activeBotId, prompt.id, false);
        }
      },
      execute: () => llmApi.activatePrompt(activeBotId, prompt.id),
      onSuccess: () => {
        notifications.show({
          color: 'teal',
          title: t('prompts.activateSuccessTitle'),
          message: t('prompts.activateSuccessMsg', {
            profile: prompt.profile,
            version: prompt.version,
          }),
        });
        void fetchPrompts(activeBotId);
        void fetchStatus(activeBotId);
      },
      errorTitle: t('prompts.activateRollbackTitle'),
    });
  };

  const handleCreatePrompt = form.onSubmit(async (values) => {
    if (!activeBotId) {
      return;
    }
    setSaving(true);
    try {
      const created = await llmApi.createPrompt(activeBotId, {
        profile: values.profile.trim(),
        version: values.version.trim() || null,
        system_template: values.system_template,
        user_template: values.user_template,
        required_vars: values.required_vars,
        temperature: values.temperature,
        max_tokens: values.max_tokens,
        allow_thinking: values.allow_thinking,
      });
      notifications.show({
        color: 'teal',
        message: t('prompts.createSuccess', {
          profile: created.profile,
          version: created.version,
        }),
      });
      form.setFieldValue('version', '');
      await fetchPrompts(activeBotId);
      void fetchStatus(activeBotId);
    } catch (err) {
      notifications.show({
        color: 'red',
        message: extractApiError(err, t('common.unknownError')),
      });
    } finally {
      setSaving(false);
    }
  });

  const runPreview = async (runRealAi: boolean) => {
    if (!activeBotId) {
      return;
    }
    if (runRealAi && probeBusy) {
      return;
    }
    setPreviewError(null);
    if (runRealAi) {
      setPreviewAiRunning(true);
    } else {
      setPreviewLoading(true);
    }
    try {
      const res = await llmApi.previewPrompt(activeBotId, {
        system_template: previewDraft.system_template,
        user_template: previewDraft.user_template,
        required_vars: previewDraft.required_vars,
        source_trace_id: sourceTraceId.trim() || null,
        run_real_ai: runRealAi,
        provider_id: previewProviderId || null,
      });
      setPreviewResult(res);
    } catch (err) {
      if (!isAbortError(err)) {
        setPreviewError(extractApiError(err, t('common.unknownError')));
      }
    } finally {
      setPreviewLoading(false);
      setPreviewAiRunning(false);
    }
  };

  if (!activeBotId) {
    return (
      <Alert color="blue" variant="light">
        <Text size="sm">{t('common.noBot')}</Text>
      </Alert>
    );
  }

  return (
    <Stack gap="md" miw={0} data-testid="llm-prompts-page">
      <Group justify="space-between" align="center" wrap="wrap" gap="sm">
        <Title order={3}>{t('prompts.title')}</Title>
        <Group gap="xs" wrap="wrap">
          <Button
            size="xs"
            variant="default"
            leftSection={<IconRefresh size={14} />}
            loading={loading}
            onClick={() => void loadData()}
          >
            {t('common.refresh')}
          </Button>
          <Button
            size="xs"
            variant="light"
            leftSection={<IconGitCompare size={14} />}
            disabled={prompts.length < 2}
            onClick={() => handleOpenDiff()}
            data-testid="open-prompt-diff-btn"
          >
            {t('prompts.diffButton')}
          </Button>
        </Group>
      </Group>

      {error ? (
        <Alert color="red" variant="light" icon={<IconAlertTriangle size={16} />}>
          <Text size="sm">{error}</Text>
        </Alert>
      ) : null}

      <Grid gutter="md" align="flex-start">
        {/* Left: Immutable Version Registry */}
        <Grid.Col span={{ base: 12, lg: 5 }} miw={0}>
          <Card withBorder radius="md" p="sm">
            <Stack gap="sm" miw={0}>
              <Group justify="space-between" wrap="nowrap">
                <Title order={5}>{t('prompts.versionListTitle')}</Title>
                <Badge
                  size="sm"
                  variant="light"
                  color="gray"
                  style={{ flexShrink: 0, whiteSpace: 'nowrap' }}
                >
                  {prompts.length}
                </Badge>
              </Group>

              {showSkeleton ? (
                <Stack gap="xs">
                  <Skeleton height={40} />
                  <Skeleton height={40} />
                  <Skeleton height={40} />
                </Stack>
              ) : prompts.length === 0 ? (
                <Text size="sm" c="dimmed" ta="center" py="lg">
                  {t('prompts.empty')}
                </Text>
              ) : (
                <Table.ScrollContainer minWidth={420}>
                  <Table striped highlightOnHover verticalSpacing="xs">
                    <Table.Thead>
                      <Table.Tr>
                        <Table.Th style={{ whiteSpace: 'nowrap' }}>
                          {t('prompts.columns.version')}
                        </Table.Th>
                        <Table.Th style={{ whiteSpace: 'nowrap' }}>
                          {t('prompts.columns.hash')}
                        </Table.Th>
                        <Table.Th style={{ whiteSpace: 'nowrap' }}>
                          {t('prompts.columns.status')}
                        </Table.Th>
                        <Table.Th style={{ whiteSpace: 'nowrap' }}>
                          {t('prompts.columns.actions')}
                        </Table.Th>
                      </Table.Tr>
                    </Table.Thead>
                    <Table.Tbody>
                      {prompts.map((prompt) => (
                        <Table.Tr key={prompt.id} data-testid={`prompt-row-${prompt.id}`}>
                          <Table.Td>
                            <Tooltip
                              label={`${prompt.profile}@${prompt.version} · T=${prompt.temperature} · ${prompt.max_tokens} tok · ${formatUtcTimestamp(prompt.created_at)}`}
                            >
                              <Text size="xs" fw={600} truncate="end" maw={140}>
                                {prompt.profile}@{prompt.version}
                              </Text>
                            </Tooltip>
                          </Table.Td>
                          <Table.Td>
                            <Group gap={4} wrap="nowrap">
                              <Code>{shortHash(prompt.prompt_hash, 8)}</Code>
                              <CopyButton value={prompt.prompt_hash} timeout={1500}>
                                {({ copied, copy }) => (
                                  <Tooltip label={copied ? t('common.copied') : t('common.copy')}>
                                    <ActionIcon
                                      size="xs"
                                      variant="subtle"
                                      onClick={copy}
                                      aria-label={t('common.copy')}
                                    >
                                      {copied ? <IconCheck size={12} /> : <IconCopy size={12} />}
                                    </ActionIcon>
                                  </Tooltip>
                                )}
                              </CopyButton>
                            </Group>
                          </Table.Td>
                          <Table.Td>
                            {prompt.is_active ? (
                              <Badge
                                size="xs"
                                color="teal"
                                variant="filled"
                                style={{ flexShrink: 0, whiteSpace: 'nowrap' }}
                              >
                                {t('common.active')}
                              </Badge>
                            ) : (
                              <Text size="xs" c="dimmed">
                                —
                              </Text>
                            )}
                          </Table.Td>
                          <Table.Td>
                            <Group gap={4} wrap="nowrap">
                              {!prompt.is_active ? (
                                <Button
                                  size="compact-xs"
                                  variant="light"
                                  color="teal"
                                  onClick={() => void handleActivatePrompt(prompt)}
                                  data-testid={`activate-prompt-${prompt.id}`}
                                >
                                  {t('common.activate')}
                                </Button>
                              ) : null}
                              <Tooltip label={t('prompts.loadIntoEditor')}>
                                <ActionIcon
                                  size="sm"
                                  variant="default"
                                  aria-label={t('prompts.loadIntoEditor')}
                                  onClick={() => handleLoadIntoEditor(prompt)}
                                >
                                  <IconSparkles size={14} />
                                </ActionIcon>
                              </Tooltip>
                              <Tooltip label={t('prompts.diffButton')}>
                                <ActionIcon
                                  size="sm"
                                  variant="default"
                                  aria-label={t('prompts.diffButton')}
                                  disabled={prompts.length < 2}
                                  onClick={() => handleOpenDiff(prompt)}
                                >
                                  <IconFileDiff size={14} />
                                </ActionIcon>
                              </Tooltip>
                              <Tooltip label={t('prompts.previewButton')}>
                                <ActionIcon
                                  size="sm"
                                  variant="light"
                                  color="blue"
                                  aria-label={t('prompts.previewButton')}
                                  onClick={() =>
                                    handleOpenPreview({
                                      system_template: prompt.system_template,
                                      user_template: prompt.user_template,
                                      required_vars: [...prompt.required_vars],
                                    })
                                  }
                                >
                                  <IconEye size={14} />
                                </ActionIcon>
                              </Tooltip>
                            </Group>
                          </Table.Td>
                        </Table.Tr>
                      ))}
                    </Table.Tbody>
                  </Table>
                </Table.ScrollContainer>
              )}
            </Stack>
          </Card>
        </Grid.Col>

        {/* Right: Immutable New Version Editor */}
        <Grid.Col span={{ base: 12, lg: 7 }} miw={0}>
          <Card withBorder radius="md" p="md">
            <form onSubmit={handleCreatePrompt}>
              <Stack gap="sm" miw={0}>
                <Title order={5}>{t('prompts.editorTitle')}</Title>

                <SimpleGrid cols={{ base: 1, sm: 2 }} spacing="sm">
                  <TextInput
                    label={t('prompts.form.profileLabel')}
                    placeholder={t('prompts.form.profilePlaceholder')}
                    required
                    {...form.getInputProps('profile')}
                  />
                  <TextInput
                    label={t('prompts.form.versionLabel')}
                    placeholder={t('prompts.form.versionPlaceholder')}
                    {...form.getInputProps('version')}
                  />
                </SimpleGrid>

                <Card withBorder radius="sm" p="xs">
                  <Stack gap="xs" miw={0}>
                    <Text size="xs" fw={600} c="dimmed">
                      {t('prompts.form.varsInsertTitle')}
                    </Text>
                    <Group gap={4} wrap="wrap">
                      {ALLOWED_PROMPT_VARS.map((varName) => (
                        <Button
                          key={varName}
                          size="compact-xs"
                          variant="default"
                          ff="monospace"
                          onClick={() => handleInsertVar(varName)}
                        >
                          {`{{ ${varName} }}`}
                        </Button>
                      ))}
                    </Group>
                  </Stack>
                </Card>

                <Textarea
                  label={t('prompts.form.systemLabel')}
                  placeholder={t('prompts.form.systemPlaceholder')}
                  required
                  autosize
                  minRows={4}
                  maxRows={12}
                  ff="monospace"
                  {...form.getInputProps('system_template')}
                />

                <Textarea
                  label={t('prompts.form.userLabel')}
                  placeholder={t('prompts.form.userPlaceholder')}
                  required
                  autosize
                  minRows={6}
                  maxRows={14}
                  ff="monospace"
                  {...form.getInputProps('user_template')}
                />

                <MultiSelect
                  label={t('prompts.form.requiredVarsLabel')}
                  placeholder={t('prompts.form.requiredVarsPlaceholder')}
                  data={ALLOWED_VAR_OPTIONS}
                  searchable
                  clearable
                  {...form.getInputProps('required_vars')}
                />

                <SimpleGrid cols={{ base: 1, sm: 3 }} spacing="sm" verticalSpacing="sm">
                  <NumberInput
                    label={t('prompts.form.temperatureLabel')}
                    min={0}
                    max={2}
                    step={0.05}
                    decimalScale={2}
                    {...form.getInputProps('temperature')}
                  />
                  <NumberInput
                    label={t('prompts.form.maxTokensLabel')}
                    min={32}
                    max={8192}
                    step={64}
                    {...form.getInputProps('max_tokens')}
                  />
                  <Stack justify="flex-end" pb={4}>
                    <Switch
                      label={t('prompts.form.allowThinkingLabel')}
                      {...form.getInputProps('allow_thinking', { type: 'checkbox' })}
                    />
                  </Stack>
                </SimpleGrid>

                <Divider my={4} />

                <Group justify="flex-end" gap="xs" wrap="wrap">
                  <Button
                    variant="light"
                    color="blue"
                    leftSection={<IconEye size={14} />}
                    onClick={() =>
                      handleOpenPreview({
                        system_template: form.values.system_template,
                        user_template: form.values.user_template,
                        required_vars: [...form.values.required_vars],
                      })
                    }
                    data-testid="preview-draft-btn"
                  >
                    {t('prompts.form.previewDraftButton')}
                  </Button>
                  <Button
                    type="submit"
                    leftSection={<IconPlus size={14} />}
                    loading={saving}
                    data-testid="create-prompt-btn"
                  >
                    {t('prompts.form.submitButton')}
                  </Button>
                </Group>
              </Stack>
            </form>
          </Card>
        </Grid.Col>
      </Grid>

      {/* Diff Drawer */}
      <Drawer
        opened={diffOpened}
        onClose={() => setDiffOpened(false)}
        position="right"
        size="xl"
        title={<Text fw={700}>{t('prompts.diff.title')}</Text>}
        data-testid="prompt-diff-drawer"
      >
        <Stack gap="md" miw={0}>
          <Group align="flex-end" gap="xs" wrap="wrap">
            <Select
              style={{ flex: 1, minWidth: 200 }}
              label={t('prompts.diff.fromLabel')}
              data={promptSelectOptions}
              value={diffFromId}
              onChange={setDiffFromId}
            />
            <Tooltip label={t('prompts.diff.swapButton')}>
              <ActionIcon
                variant="default"
                size="lg"
                mb={1}
                aria-label={t('prompts.diff.swapButton')}
                onClick={() => {
                  const prevFrom = diffFromId;
                  setDiffFromId(diffAgainstId);
                  setDiffAgainstId(prevFrom);
                }}
              >
                <IconArrowsExchange size={16} />
              </ActionIcon>
            </Tooltip>
            <Select
              style={{ flex: 1, minWidth: 200 }}
              label={t('prompts.diff.againstLabel')}
              data={promptSelectOptions}
              value={diffAgainstId}
              onChange={setDiffAgainstId}
            />
          </Group>

          {diffError ? (
            <Alert color="red" variant="light" icon={<IconAlertTriangle size={16} />}>
              <Text size="sm">{diffError}</Text>
            </Alert>
          ) : null}

          {!diffFromId || !diffAgainstId ? (
            <Text size="sm" c="dimmed">
              {t('prompts.diff.selectTwoHint')}
            </Text>
          ) : diffLoading ? (
            <Stack gap="sm">
              <Skeleton height={120} />
              <Skeleton height={160} />
            </Stack>
          ) : diffData ? (
            <Stack gap="md" miw={0}>
              <Stack gap={4} miw={0}>
                <Text size="sm" fw={600}>
                  {t('prompts.diff.systemDiffTitle')}
                </Text>
                {diffData.system_diff.trim() ? (
                  <CodeHighlight
                    code={diffData.system_diff}
                    language="diff"
                    withBorder
                    radius="sm"
                    copyLabel={t('common.copy')}
                    copiedLabel={t('common.copied')}
                  />
                ) : (
                  <Alert color="gray" variant="light">
                    <Text size="xs">{t('prompts.diff.noChanges')}</Text>
                  </Alert>
                )}
              </Stack>

              <Stack gap={4} miw={0}>
                <Text size="sm" fw={600}>
                  {t('prompts.diff.userDiffTitle')}
                </Text>
                {diffData.user_diff.trim() ? (
                  <CodeHighlight
                    code={diffData.user_diff}
                    language="diff"
                    withBorder
                    radius="sm"
                    copyLabel={t('common.copy')}
                    copiedLabel={t('common.copied')}
                  />
                ) : (
                  <Alert color="gray" variant="light">
                    <Text size="xs">{t('prompts.diff.noChanges')}</Text>
                  </Alert>
                )}
              </Stack>
            </Stack>
          ) : null}
        </Stack>
      </Drawer>

      {/* Preview & Dry-Run Drawer */}
      <Drawer
        opened={previewOpened}
        onClose={() => setPreviewOpened(false)}
        position="right"
        size="xl"
        title={<Text fw={700}>{t('prompts.preview.title')}</Text>}
        data-testid="prompt-preview-drawer"
      >
        <Stack gap="md" miw={0}>
          {probeBusy ? (
            <Alert color="blue" variant="light">
              <Text size="xs">{t('common.probeBusyHint')}</Text>
            </Alert>
          ) : null}

          <SimpleGrid cols={{ base: 1, sm: 2 }} spacing="sm">
            <TextInput
              label={t('prompts.preview.sourceTraceLabel')}
              placeholder={t('prompts.preview.sourceTracePlaceholder')}
              value={sourceTraceId}
              onChange={(e) => setSourceTraceId(e.currentTarget.value)}
            />
            <Select
              label={t('prompts.preview.recentTracesLabel')}
              placeholder={t('prompts.preview.sourceTracePlaceholder')}
              data={recentTraceOptions}
              value={sourceTraceId || null}
              onChange={(v) => setSourceTraceId(v ?? '')}
              clearable
              searchable
            />
          </SimpleGrid>

          <Select
            label={t('prompts.preview.providerLabel')}
            placeholder={t('prompts.preview.providerPlaceholder')}
            data={providerSelectOptions}
            value={previewProviderId}
            onChange={setPreviewProviderId}
            clearable
          />

          <Group gap="xs" wrap="wrap">
            <Button
              size="xs"
              variant="default"
              leftSection={<IconEye size={14} />}
              loading={previewLoading}
              onClick={() => void runPreview(false)}
              data-testid="preview-render-btn"
            >
              {t('prompts.preview.renderButton')}
            </Button>
            <Button
              size="xs"
              color="teal"
              leftSection={<IconPlayerPlay size={14} />}
              disabled={probeBusy}
              loading={previewAiRunning}
              onClick={() => void runPreview(true)}
              data-testid="preview-run-ai-btn"
            >
              {t('prompts.preview.runRealAiButton')}
            </Button>
          </Group>

          {previewError ? (
            <Alert color="red" variant="light" icon={<IconAlertTriangle size={16} />}>
              <Text size="sm">{previewError}</Text>
            </Alert>
          ) : null}

          {previewResult ? (
            <Stack gap="md" miw={0}>
              <Group gap="xs" wrap="wrap">
                <Badge
                  size="sm"
                  variant="light"
                  color="blue"
                  style={{ flexShrink: 0, whiteSpace: 'nowrap' }}
                >
                  {t('prompts.preview.estimatedTokens', {
                    count: previewResult.estimated_tokens,
                  })}
                </Badge>
              </Group>

              {previewResult.missing_vars.length > 0 ? (
                <Alert
                  color="orange"
                  variant="light"
                  icon={<IconAlertTriangle size={16} />}
                  title={t('prompts.preview.missingVarsTitle')}
                >
                  <Text size="xs">
                    {t('prompts.preview.missingVarsDesc', {
                      vars: previewResult.missing_vars.join(', '),
                    })}
                  </Text>
                </Alert>
              ) : null}

              <Stack gap={4} miw={0}>
                <Text size="xs" fw={600} c="dimmed">
                  {t('prompts.preview.renderedSystemTitle')}
                </Text>
                <ScrollArea.Autosize mah={200}>
                  <Code block>{previewResult.rendered_system}</Code>
                </ScrollArea.Autosize>
              </Stack>

              <Stack gap={4} miw={0}>
                <Text size="xs" fw={600} c="dimmed">
                  {t('prompts.preview.renderedUserTitle')}
                </Text>
                <ScrollArea.Autosize mah={240}>
                  <Code block>{previewResult.rendered_user}</Code>
                </ScrollArea.Autosize>
              </Stack>

              {previewResult.ai_result ? (
                <Stack gap="sm" miw={0}>
                  <Alert
                    color={previewResult.ai_result.ok ? 'teal' : 'red'}
                    variant="light"
                    icon={
                      previewResult.ai_result.ok ? (
                        <IconCheck size={16} />
                      ) : (
                        <IconAlertTriangle size={16} />
                      )
                    }
                    title={
                      previewResult.ai_result.ok
                        ? t('prompts.preview.aiResultTitleOk')
                        : t('prompts.preview.aiResultTitleFail')
                    }
                  >
                    <Stack gap="xs">
                      <Group gap="xs" wrap="wrap">
                        <Badge
                          size="xs"
                          variant="light"
                          color={errorBadgeColor(previewResult.ai_result.error_class)}
                          style={{ flexShrink: 0, whiteSpace: 'nowrap' }}
                        >
                          {previewResult.ai_result.error_class}
                        </Badge>
                        <Badge
                          size="xs"
                          variant="outline"
                          color="blue"
                          style={{ flexShrink: 0, whiteSpace: 'nowrap' }}
                        >
                          {formatNullableMs(previewResult.ai_result.latency_ms)}
                        </Badge>
                        {previewResult.ai_result.http_status !== null ? (
                          <Badge
                            size="xs"
                            variant="outline"
                            style={{ flexShrink: 0, whiteSpace: 'nowrap' }}
                          >
                            HTTP {previewResult.ai_result.http_status}
                          </Badge>
                        ) : null}
                        <Badge
                          size="xs"
                          variant="light"
                          color="gray"
                          style={{ flexShrink: 0, whiteSpace: 'nowrap' }}
                        >
                          {t('prompts.preview.tokensUsage', {
                            prompt: previewResult.ai_result.prompt_tokens,
                            completion: previewResult.ai_result.completion_tokens,
                          })}
                        </Badge>
                      </Group>
                      {previewResult.ai_result.error_detail ? (
                        <Text size="xs">{previewResult.ai_result.error_detail}</Text>
                      ) : null}
                    </Stack>
                  </Alert>

                  {previewResult.ai_result.parsed_decision ? (
                    <Stack gap={4} miw={0}>
                      <Text size="xs" fw={600} c="dimmed">
                        {t('prompts.preview.parsedDecisionTitle')}
                      </Text>
                      <CodeHighlight
                        code={JSON.stringify(previewResult.ai_result.parsed_decision, null, 2)}
                        language="json"
                        withBorder
                        radius="sm"
                        copyLabel={t('common.copy')}
                        copiedLabel={t('common.copied')}
                      />
                    </Stack>
                  ) : null}

                  {previewResult.ai_result.thinking_text ? (
                    <Stack gap={4} miw={0}>
                      <Text size="xs" fw={600} c="dimmed">
                        {t('prompts.preview.thinkingTitle')}
                      </Text>
                      <ScrollArea.Autosize mah={200}>
                        <Code block>{previewResult.ai_result.thinking_text}</Code>
                      </ScrollArea.Autosize>
                    </Stack>
                  ) : null}

                  {previewResult.ai_result.raw_output ? (
                    <Stack gap={4} miw={0}>
                      <Text size="xs" fw={600} c="dimmed">
                        {t('prompts.preview.rawOutputTitle')}
                      </Text>
                      <ScrollArea.Autosize mah={200}>
                        <Code block>{previewResult.ai_result.raw_output}</Code>
                      </ScrollArea.Autosize>
                    </Stack>
                  ) : null}
                </Stack>
              ) : null}
            </Stack>
          ) : null}
        </Stack>
      </Drawer>
    </Stack>
  );
}
