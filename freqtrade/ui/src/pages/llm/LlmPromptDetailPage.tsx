import { useCallback, useEffect, useMemo, useState } from 'react';
import { CodeHighlight } from '@mantine/code-highlight';
import {
  ActionIcon,
  Alert,
  Badge,
  Button,
  Code,
  CopyButton,
  Divider,
  Group,
  Paper,
  ScrollArea,
  SegmentedControl,
  Select,
  SimpleGrid,
  Skeleton,
  Stack,
  Tabs,
  Text,
  TextInput,
  Tooltip,
} from '@mantine/core';
import { notifications } from '@mantine/notifications';
import {
  IconAlertTriangle,
  IconArrowsExchange,
  IconCheck,
  IconCopy,
  IconEye,
  IconGitFork,
  IconLink,
  IconPlayerPlay,
  IconTrash,
} from '@tabler/icons-react';
import { useTranslation } from 'react-i18next';
import { useNavigate, useParams } from 'react-router-dom';
import {
  errorBadgeColor,
  formatUtcTimestamp,
  isAbortError,
  shortHash,
} from '@/components/llm/formatters';
import { LlmDeleteConfirmModal } from '@/components/llm/LlmDeleteConfirmModal';
import { parseLlmStructuredError } from '@/components/llm/LlmErrorHelpers';
import { LlmPageHeader } from '@/components/llm/LlmPageHeader';
import { PromptFormModal } from '@/components/llm/PromptFormModal';
import { StrategyBindingModal } from '@/components/llm/StrategyBindingModal';
import { llmApi } from '@/core/api/llmApi';
import { useProbeBusy } from '@/core/api/probeGate';
import { formatNullableMs } from '@/core/state/selectors';
import type {
  AuditLogItemOut,
  LLMRole,
  PromptDiffOut,
  PromptPreviewResponse,
  PromptVersionOut,
  StrategyBindingOut,
} from '@/core/api/types';
import { resourceCoordinator } from '@/core/state/epochResource';
import { useBotStore } from '@/store/botStore';
import { useLlmStore } from '@/store/llmStore';

export function LlmPromptDetailPage() {
  const { t } = useTranslation('llm');
  const navigate = useNavigate();
  const { promptId } = useParams<{ promptId: string }>();

  const activeBotId = useBotStore((s) => s.activeBotId);
  const runtime = useBotStore((s) => (activeBotId ? s.runtimeByBot[activeBotId] : undefined));
  const botLlm = useLlmStore((s) => (activeBotId ? s.byBot[activeBotId] : undefined));
  const fetchPromptsStore = useLlmStore((s) => s.fetchPrompts);
  const fetchProvidersStore = useLlmStore((s) => s.fetchProviders);
  const fetchBindingsStore = useLlmStore((s) => s.fetchBindings);
  const fetchStatusStore = useLlmStore((s) => s.fetchStatus);

  const prompts = useMemo(() => botLlm?.prompts ?? [], [botLlm?.prompts]);
  const providers = useMemo(() => botLlm?.providers ?? [], [botLlm?.providers]);
  const bindings = useMemo(() => botLlm?.bindings ?? [], [botLlm?.bindings]);
  const bindingsMeta = botLlm?.bindingsMeta ?? null;
  const currentStrategy =
    botLlm?.selectedStrategy ??
    botLlm?.status?.active_strategy ??
    bindingsMeta?.quant_strategy ??
    runtime?.showConfig?.strategy ??
    null;

  const probeBusy = useProbeBusy(activeBotId);

  const [prompt, setPrompt] = useState<PromptVersionOut | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [activeTab, setActiveTab] = useState<string>('content');

  // Modals
  const [forkOpen, setForkOpen] = useState(false);
  const [bindOpen, setBindOpen] = useState(false);
  const [deleteOpen, setDeleteOpen] = useState(false);
  const [deleting, setDeleting] = useState(false);

  // Diff state
  const [diffAgainstId, setDiffAgainstId] = useState<string | null>(null);
  const [diffSwapped, setDiffSwapped] = useState(false);
  const [diffLoading, setDiffLoading] = useState(false);
  const [diffError, setDiffError] = useState<string | null>(null);
  const [diffData, setDiffData] = useState<PromptDiffOut | null>(null);

  // Preview state
  const [previewRole, setPreviewRole] = useState<LLMRole>('reviewer');
  const [previewProviderId, setPreviewProviderId] = useState<string | null>(null);
  const [sourceTraceId, setSourceTraceId] = useState('');
  const [recentTraces, setRecentTraces] = useState<AuditLogItemOut[]>([]);
  const [previewLoading, setPreviewLoading] = useState(false);
  const [previewAiRunning, setPreviewAiRunning] = useState(false);
  const [previewError, setPreviewError] = useState<string | null>(null);
  const [previewResult, setPreviewResult] = useState<PromptPreviewResponse | null>(null);

  const loadDetail = useCallback(async () => {
    if (!activeBotId || !promptId) {
      return;
    }
    setLoading(true);
    setError(null);
    const token = resourceCoordinator.begin(`llm-prompt-detail:${activeBotId}`, activeBotId);
    try {
      const [detail] = await Promise.all([
        llmApi.getPrompt(activeBotId, promptId, { signal: token.signal }),
        fetchPromptsStore(activeBotId, true),
        fetchProvidersStore(activeBotId),
        fetchStatusStore(activeBotId),
        fetchBindingsStore(activeBotId),
      ]);
      if (resourceCoordinator.isCurrent(token)) {
        setPrompt(detail);
        setPreviewRole(detail.role ?? 'reviewer');
      }
    } catch (err) {
      if (!isAbortError(err)) {
        setError(parseLlmStructuredError(err, t).message);
      }
    } finally {
      if (resourceCoordinator.isCurrent(token)) {
        setLoading(false);
      }
    }
  }, [
    activeBotId,
    promptId,
    fetchBindingsStore,
    fetchPromptsStore,
    fetchProvidersStore,
    fetchStatusStore,
    t,
  ]);

  useEffect(() => {
    void loadDetail();
    return () => {
      if (activeBotId) {
        resourceCoordinator.abort(`llm-prompt-detail:${activeBotId}`);
        resourceCoordinator.abort(`llm-prompt-diff:${activeBotId}`);
        resourceCoordinator.abort(`llm-preview-traces:${activeBotId}`);
      }
    };
  }, [activeBotId, loadDetail]);

  // Default provider & compare target
  useEffect(() => {
    if (!previewProviderId && providers.length > 0) {
      const activeProv = providers.find((p) => p.is_active) ?? providers[0];
      setPreviewProviderId(activeProv?.id ?? null);
    }
  }, [previewProviderId, providers]);

  useEffect(() => {
    if (!prompt || diffAgainstId) {
      return;
    }
    const other = prompts.find((p) => p.id !== prompt.id && !p.is_archived);
    if (other) {
      setDiffAgainstId(other.id);
    }
  }, [prompt, prompts, diffAgainstId]);

  // Fetch diff when Diff tab active
  useEffect(() => {
    if (!activeBotId || !prompt || activeTab !== 'diff' || !diffAgainstId) {
      return;
    }
    const fromId = diffSwapped ? diffAgainstId : prompt.id;
    const toId = diffSwapped ? prompt.id : diffAgainstId;
    if (fromId === toId) {
      setDiffData(null);
      return;
    }
    const token = resourceCoordinator.begin(`llm-prompt-diff:${activeBotId}`, activeBotId);
    setDiffLoading(true);
    setDiffError(null);
    llmApi
      .diffPrompts(activeBotId, fromId, toId, { signal: token.signal })
      .then((res) => {
        if (resourceCoordinator.isCurrent(token)) {
          setDiffData(res);
        }
      })
      .catch((err) => {
        if (!isAbortError(err) && resourceCoordinator.isCurrent(token)) {
          setDiffError(parseLlmStructuredError(err, t).message);
        }
      })
      .finally(() => {
        if (resourceCoordinator.isCurrent(token)) {
          setDiffLoading(false);
        }
      });
  }, [activeBotId, prompt, activeTab, diffAgainstId, diffSwapped, t]);

  // Fetch recent traces when Preview tab active
  useEffect(() => {
    if (!activeBotId || activeTab !== 'preview' || recentTraces.length > 0) {
      return;
    }
    const token = resourceCoordinator.begin(`llm-preview-traces:${activeBotId}`, activeBotId);
    llmApi
      .listLogs(activeBotId, { limit: 20, offset: 0 }, { signal: token.signal })
      .then((res) => {
        if (resourceCoordinator.isCurrent(token)) {
          setRecentTraces(res.items);
        }
      })
      .catch(() => {
        // Non-fatal
      });
  }, [activeBotId, activeTab, recentTraces.length]);

  const compareOptions = useMemo(
    () =>
      prompts
        .filter((p) => p.id !== prompt?.id)
        .map((p) => ({
          value: p.id,
          label: `${p.profile}@${p.version} (${shortHash(p.prompt_hash, 8)})`,
        })),
    [prompts, prompt?.id],
  );

  const providerOptions = useMemo(
    () => providers.map((p) => ({ value: p.id, label: `${p.name} (${p.model})` })),
    [providers],
  );

  const recentTraceOptions = useMemo(
    () =>
      recentTraces.map((item) => ({
        value: item.trace_id,
        label: `${item.pair} · ${item.action} · ${shortHash(item.trace_id, 8)}`,
      })),
    [recentTraces],
  );

  const existingRoleBinding = useMemo<StrategyBindingOut | null>(() => {
    if (!prompt) {
      return null;
    }
    return bindings.find((b) => b.role === (prompt.role ?? 'reviewer')) ?? null;
  }, [bindings, prompt]);

  const runPreview = async (runRealAi: boolean) => {
    if (!activeBotId || !prompt) {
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
        system_template: prompt.system_template,
        user_template: prompt.user_template,
        role: previewRole,
        required_vars: [...prompt.required_vars],
        source_trace_id: sourceTraceId.trim() || null,
        run_real_ai: runRealAi,
        provider_id: previewProviderId || null,
      });
      setPreviewResult(res);
    } catch (err) {
      if (!isAbortError(err)) {
        setPreviewError(parseLlmStructuredError(err, t).message);
      }
    } finally {
      setPreviewLoading(false);
      setPreviewAiRunning(false);
    }
  };

  const handleConfirmDelete = async () => {
    if (!activeBotId || !prompt) {
      return;
    }
    setDeleting(true);
    try {
      const res = await llmApi.deletePrompt(activeBotId, prompt.id);
      notifications.show({
        color: res.disposition === 'archived' ? 'orange' : 'teal',
        message:
          res.disposition === 'archived'
            ? t('prompts.deleteModal.archivedSuccess', {
                name: `${prompt.profile}@${prompt.version}`,
              })
            : t('prompts.deleteModal.deletedSuccess', {
                name: `${prompt.profile}@${prompt.version}`,
              }),
      });
      setDeleteOpen(false);
      navigate('/llm/prompts');
    } catch (err) {
      notifications.show({
        color: 'red',
        message: parseLlmStructuredError(err, t).message,
      });
    } finally {
      setDeleting(false);
    }
  };

  const deleteModalProps = useMemo(() => {
    if (!prompt) {
      return null;
    }
    const name = `${prompt.profile}@${prompt.version}`;
    const boundRoles = prompt.bound_roles ?? [];
    const auditCnt = prompt.audit_log_count ?? 0;
    const evalCnt = prompt.eval_run_count ?? 0;

    if (boundRoles.length > 0 || prompt.is_active) {
      return {
        mode: 'blocked' as const,
        targetName: name,
        title: t('prompts.deleteModal.blockedTitle'),
        description: t('prompts.deleteModal.blockedDesc'),
        warningText:
          boundRoles.length > 0
            ? t('prompts.deleteModal.boundList', { bindings: boundRoles.join(', ') })
            : t('prompts.deleteModal.activeBlocked'),
        confirmLabel: t('common.delete'),
      };
    }

    if (auditCnt > 0 || evalCnt > 0) {
      return {
        mode: 'archive' as const,
        targetName: name,
        title: t('prompts.deleteModal.archiveTitle'),
        description: t('prompts.deleteModal.archiveDesc'),
        warningText: t('prompts.deleteModal.archiveImpact', {
          auditCount: auditCnt,
          evalCount: evalCnt,
        }),
        confirmLabel: t('prompts.deleteModal.archiveConfirm'),
      };
    }

    return {
      mode: 'delete' as const,
      targetName: name,
      title: t('prompts.deleteModal.deleteTitle'),
      description: t('prompts.deleteModal.deleteDesc'),
      warningText: undefined,
      confirmLabel: t('prompts.deleteModal.deleteConfirm'),
    };
  }, [prompt, t]);

  if (!activeBotId) {
    return (
      <Alert color="blue" variant="light">
        <Text size="sm">{t('common.noBot')}</Text>
      </Alert>
    );
  }

  if (loading && !prompt) {
    return (
      <Stack gap="md" data-testid="llm-prompt-detail-page">
        <Skeleton height={44} />
        <Skeleton height={80} />
        <Skeleton height={320} />
      </Stack>
    );
  }

  if (error || !prompt) {
    return (
      <Stack gap="md" data-testid="llm-prompt-detail-page">
        <LlmPageHeader
          title={t('prompts.detail.notFound')}
          breadcrumbs={[
            { label: t('prompts.title'), to: '/llm/prompts' },
            { label: promptId ?? '' },
          ]}
        />
        <Alert color="red" variant="light" icon={<IconAlertTriangle size={16} />}>
          <Text size="sm">{error ?? t('prompts.detail.notFound')}</Text>
        </Alert>
      </Stack>
    );
  }

  const boundRoles = prompt.bound_roles ?? [];

  return (
    <Stack gap="lg" miw={0} data-testid="llm-prompt-detail-page">
      <LlmPageHeader
        title={`${prompt.profile}@${prompt.version}`}
        breadcrumbs={[
          { label: t('prompts.title'), to: '/llm/prompts' },
          { label: `${prompt.profile}@${prompt.version}` },
        ]}
        badges={
          <>
            <Badge
              size="sm"
              variant="light"
              color={prompt.role === 'critic' ? 'violet' : 'blue'}
            >
              {t(`roles.${prompt.role ?? 'reviewer'}`, {
                defaultValue: prompt.role ?? 'reviewer',
              })}
            </Badge>
            {prompt.is_archived ? (
              <Badge size="sm" variant="outline" color="gray">
                {t('prompts.archivedBadge')}
              </Badge>
            ) : null}
          </>
        }
        actions={
          <>
            {currentStrategy && !prompt.is_archived ? (
              <Button
                type="button"
                size="xs"
                variant="light"
                color="teal"
                leftSection={<IconLink size={14} />}
                onClick={() => setBindOpen(true)}
                data-testid="detail-bind-prompt-btn"
              >
                {t('bindings.bindButton')}
              </Button>
            ) : null}
            <Button
              type="button"
              size="xs"
              variant="default"
              leftSection={<IconGitFork size={14} />}
              onClick={() => setForkOpen(true)}
              data-testid="detail-fork-prompt-btn"
            >
              {t('prompts.forkButton')}
            </Button>
            <Button
              type="button"
              size="xs"
              variant="subtle"
              color="red"
              leftSection={<IconTrash size={14} />}
              onClick={() => setDeleteOpen(true)}
              data-testid="detail-delete-prompt-btn"
            >
              {t('common.delete')}
            </Button>
          </>
        }
      />

      {/* Compact Metadata Strip */}
      <Paper withBorder radius="md" p="md">
        <SimpleGrid cols={{ base: 2, sm: 3, lg: 6 }} spacing="md">
          <Stack gap={2}>
            <Text size="xs" c="dimmed">
              {t('prompts.columns.hash')}
            </Text>
            <Group gap={4} wrap="nowrap">
              <Code>{shortHash(prompt.prompt_hash, 10)}</Code>
              <CopyButton value={prompt.prompt_hash} timeout={1500}>
                {({ copied, copy }) => (
                  <Tooltip label={copied ? t('common.copied') : t('common.copy')}>
                    <ActionIcon size="xs" variant="subtle" color="gray" onClick={copy}>
                      {copied ? <IconCheck size={12} /> : <IconCopy size={12} />}
                    </ActionIcon>
                  </Tooltip>
                )}
              </CopyButton>
            </Group>
          </Stack>

          <Stack gap={2}>
            <Text size="xs" c="dimmed">
              Temperature
            </Text>
            <Text size="sm" fw={600} ff="monospace">
              {prompt.temperature}
            </Text>
          </Stack>

          <Stack gap={2}>
            <Text size="xs" c="dimmed">
              Max Tokens
            </Text>
            <Text size="sm" fw={600} ff="monospace">
              {prompt.max_tokens}
            </Text>
          </Stack>

          <Stack gap={2}>
            <Text size="xs" c="dimmed">
              {t('prompts.detail.thinkingLabel')}
            </Text>
            <Text size="sm" fw={600}>
              {prompt.allow_thinking ? t('common.yes') : t('common.no')}
            </Text>
          </Stack>

          <Stack gap={2}>
            <Text size="xs" c="dimmed">
              {t('prompts.detail.referencesLabel')}
            </Text>
            <Text size="xs" ff="monospace">
              {t('prompts.detail.referencesValue', {
                auditCount: prompt.audit_log_count ?? 0,
                evalCount: prompt.eval_run_count ?? 0,
              })}
            </Text>
          </Stack>

          <Stack gap={2}>
            <Text size="xs" c="dimmed">
              {t('prompts.columns.createdAt')}
            </Text>
            <Text size="xs" ff="monospace">
              {formatUtcTimestamp(prompt.created_at)}
            </Text>
          </Stack>
        </SimpleGrid>

        {boundRoles.length > 0 ? (
          <>
            <Divider my="sm" />
            <Group gap="xs" align="center" wrap="wrap">
              <Text size="xs" c="dimmed">
                {t('prompts.columns.binding')}:
              </Text>
              {boundRoles.map((label) => (
                <Badge key={label} size="xs" variant="light" color="teal">
                  {label}
                </Badge>
              ))}
            </Group>
          </>
        ) : null}
      </Paper>

      <Tabs value={activeTab} onChange={(v) => setActiveTab(v ?? 'content')}>
        <Tabs.List>
          <Tabs.Tab value="content" data-testid="prompt-detail-tab-content">
            {t('prompts.detail.tabContent')}
          </Tabs.Tab>
          <Tabs.Tab value="diff" data-testid="prompt-detail-tab-diff">
            {t('prompts.detail.tabDiff')}
          </Tabs.Tab>
          <Tabs.Tab value="preview" data-testid="prompt-detail-tab-preview">
            {t('prompts.detail.tabPreview')}
          </Tabs.Tab>
        </Tabs.List>

        {/* Tab 1: Full Template Content */}
        <Tabs.Panel value="content" pt="md">
          <Stack gap="lg" miw={0}>
            <Stack gap="xs" miw={0}>
              <Text size="sm" fw={600}>
                {t('prompts.form.systemLabel')}
              </Text>
              <CodeHighlight
                code={prompt.system_template}
                language="markdown"
                withBorder
                radius="md"
                copyLabel={t('common.copy')}
                copiedLabel={t('common.copied')}
              />
            </Stack>

            <Stack gap="xs" miw={0}>
              <Text size="sm" fw={600}>
                {t('prompts.form.userLabel')}
              </Text>
              <CodeHighlight
                code={prompt.user_template}
                language="markdown"
                withBorder
                radius="md"
                copyLabel={t('common.copy')}
                copiedLabel={t('common.copied')}
              />
            </Stack>

            <Stack gap="xs">
              <Text size="sm" fw={600}>
                {t('prompts.form.requiredVarsLabel')}
              </Text>
              {prompt.required_vars.length === 0 ? (
                <Text size="xs" c="dimmed">
                  {t('common.none')}
                </Text>
              ) : (
                <Group gap={6} wrap="wrap">
                  {prompt.required_vars.map((v) => (
                    <Code key={v}>{`{{ ${v} }}`}</Code>
                  ))}
                </Group>
              )}
            </Stack>
          </Stack>
        </Tabs.Panel>

        {/* Tab 2: Version Diff */}
        <Tabs.Panel value="diff" pt="md">
          <Stack gap="md" miw={0}>
            <Group align="flex-end" gap="sm" wrap="wrap">
              <Select
                label={t('prompts.diff.againstLabel')}
                placeholder={t('prompts.diff.selectTwoHint')}
                data={compareOptions}
                value={diffAgainstId}
                onChange={setDiffAgainstId}
                searchable
                style={{ minWidth: 280, flex: 1, maxWidth: 440 }}
              />
              <Button
                type="button"
                size="sm"
                variant="default"
                leftSection={<IconArrowsExchange size={14} />}
                disabled={!diffAgainstId}
                onClick={() => setDiffSwapped((s) => !s)}
              >
                {t('prompts.diff.swapButton')}
              </Button>
            </Group>

            {diffError ? (
              <Alert color="red" variant="light" icon={<IconAlertTriangle size={16} />}>
                <Text size="sm">{diffError}</Text>
              </Alert>
            ) : null}

            {!diffAgainstId ? (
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
                <Stack gap={6} miw={0}>
                  <Text size="sm" fw={600}>
                    {t('prompts.diff.systemDiffTitle')}
                  </Text>
                  {diffData.system_diff.trim() ? (
                    <CodeHighlight
                      code={diffData.system_diff}
                      language="diff"
                      withBorder
                      radius="md"
                      copyLabel={t('common.copy')}
                      copiedLabel={t('common.copied')}
                    />
                  ) : (
                    <Text size="xs" c="dimmed">
                      {t('prompts.diff.noChanges')}
                    </Text>
                  )}
                </Stack>

                <Stack gap={6} miw={0}>
                  <Text size="sm" fw={600}>
                    {t('prompts.diff.userDiffTitle')}
                  </Text>
                  {diffData.user_diff.trim() ? (
                    <CodeHighlight
                      code={diffData.user_diff}
                      language="diff"
                      withBorder
                      radius="md"
                      copyLabel={t('common.copy')}
                      copiedLabel={t('common.copied')}
                    />
                  ) : (
                    <Text size="xs" c="dimmed">
                      {t('prompts.diff.noChanges')}
                    </Text>
                  )}
                </Stack>
              </Stack>
            ) : null}
          </Stack>
        </Tabs.Panel>

        {/* Tab 3: Preview & Real AI Dry-Run */}
        <Tabs.Panel value="preview" pt="md">
          <Stack gap="md" miw={0}>
            {probeBusy ? (
              <Alert color="blue" variant="light">
                <Text size="xs">{t('common.probeBusyHint')}</Text>
              </Alert>
            ) : null}

            <Paper withBorder radius="md" p="md">
              <Stack gap="sm">
                <SimpleGrid cols={{ base: 1, sm: 3 }} spacing="sm">
                  <Stack gap={4}>
                    <Text size="xs" fw={500}>
                      {t('prompts.preview.roleLabel')}
                    </Text>
                    <SegmentedControl
                      size="xs"
                      value={previewRole}
                      onChange={(v) =>
                        setPreviewRole(v === 'critic' ? 'critic' : 'reviewer')
                      }
                      data={[
                        { value: 'reviewer', label: t('roles.reviewer') },
                        { value: 'critic', label: t('roles.critic') },
                      ]}
                    />
                  </Stack>
                  <Select
                    size="xs"
                    label={t('prompts.preview.providerLabel')}
                    placeholder={t('prompts.preview.providerPlaceholder')}
                    data={providerOptions}
                    value={previewProviderId}
                    onChange={setPreviewProviderId}
                    clearable
                  />
                  <Select
                    size="xs"
                    label={t('prompts.preview.recentTracesLabel')}
                    placeholder={t('prompts.preview.sourceTracePlaceholder')}
                    data={recentTraceOptions}
                    value={sourceTraceId || null}
                    onChange={(v) => setSourceTraceId(v ?? '')}
                    clearable
                    searchable
                  />
                </SimpleGrid>

                <Group justify="space-between" align="flex-end" wrap="wrap" gap="sm">
                  <TextInput
                    size="xs"
                    label={t('prompts.preview.sourceTraceLabel')}
                    placeholder={t('prompts.preview.sourceTracePlaceholder')}
                    value={sourceTraceId}
                    onChange={(e) => setSourceTraceId(e.currentTarget.value)}
                    style={{ flex: 1, minWidth: 220, maxWidth: 360 }}
                  />
                  <Group gap="xs">
                    <Button
                      type="button"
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
                      type="button"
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
                </Group>
              </Stack>
            </Paper>

            {previewError ? (
              <Alert color="red" variant="light" icon={<IconAlertTriangle size={16} />}>
                <Text size="sm">{previewError}</Text>
              </Alert>
            ) : null}

            {previewResult ? (
              <Stack gap="md" miw={0}>
                <Group gap="xs">
                  <Badge size="sm" variant="light" color="blue">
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

                <SimpleGrid cols={{ base: 1, lg: 2 }} spacing="md">
                  <Stack gap={4} miw={0}>
                    <Text size="xs" fw={600} c="dimmed">
                      {t('prompts.preview.renderedSystemTitle')}
                    </Text>
                    <ScrollArea.Autosize mah={260}>
                      <Code block>{previewResult.rendered_system}</Code>
                    </ScrollArea.Autosize>
                  </Stack>
                  <Stack gap={4} miw={0}>
                    <Text size="xs" fw={600} c="dimmed">
                      {t('prompts.preview.renderedUserTitle')}
                    </Text>
                    <ScrollArea.Autosize mah={260}>
                      <Code block>{previewResult.rendered_user}</Code>
                    </ScrollArea.Autosize>
                  </Stack>
                </SimpleGrid>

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
                      <Group gap="xs" wrap="wrap">
                        <Badge
                          size="xs"
                          variant="light"
                          color={errorBadgeColor(previewResult.ai_result.error_class)}
                        >
                          {previewResult.ai_result.error_class}
                        </Badge>
                        <Badge size="xs" variant="outline" color="blue">
                          {formatNullableMs(previewResult.ai_result.latency_ms)}
                        </Badge>
                        {previewResult.ai_result.http_status !== null ? (
                          <Badge size="xs" variant="outline">
                            HTTP {previewResult.ai_result.http_status}
                          </Badge>
                        ) : null}
                        <Badge size="xs" variant="light" color="gray">
                          {t('prompts.preview.tokensUsage', {
                            prompt: previewResult.ai_result.prompt_tokens,
                            completion: previewResult.ai_result.completion_tokens,
                          })}
                        </Badge>
                      </Group>
                      {previewResult.ai_result.error_detail ? (
                        <Text size="xs" mt={6}>
                          {previewResult.ai_result.error_detail}
                        </Text>
                      ) : null}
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
                          radius="md"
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
                        <ScrollArea.Autosize mah={220}>
                          <Code block>{previewResult.ai_result.thinking_text}</Code>
                        </ScrollArea.Autosize>
                      </Stack>
                    ) : null}
                  </Stack>
                ) : null}
              </Stack>
            ) : null}
          </Stack>
        </Tabs.Panel>
      </Tabs>

      {/* Fork New Version Modal */}
      <PromptFormModal
        opened={forkOpen}
        onClose={() => setForkOpen(false)}
        botId={activeBotId}
        basePrompt={prompt}
        onCreated={(created, openDetail) => {
          void fetchPromptsStore(activeBotId, true);
          if (openDetail) {
            navigate(`/llm/prompts/${encodeURIComponent(created.id)}`);
          }
        }}
      />

      {/* Bind Modal */}
      <StrategyBindingModal
        opened={bindOpen}
        onClose={() => setBindOpen(false)}
        botId={activeBotId}
        strategy={currentStrategy}
        role={prompt.role ?? 'reviewer'}
        prompts={prompts}
        providers={providers}
        existingBinding={existingRoleBinding}
        prefillPrompt={prompt}
        coldStartStatus={bindingsMeta?.cold_start_status ?? null}
        onSaved={() => void loadDetail()}
      />

      {/* Delete / Archive Confirm Modal */}
      {deleteModalProps ? (
        <LlmDeleteConfirmModal
          opened={deleteOpen}
          onClose={() => setDeleteOpen(false)}
          title={deleteModalProps.title}
          targetName={deleteModalProps.targetName}
          description={deleteModalProps.description}
          warningText={deleteModalProps.warningText}
          confirmLabel={deleteModalProps.confirmLabel}
          cancelLabel={t('common.cancel')}
          mode={deleteModalProps.mode}
          loading={deleting}
          onConfirm={handleConfirmDelete}
          testId="prompt-delete-modal"
        />
      ) : null}
    </Stack>
  );
}
