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
  Modal,
  MultiSelect,
  NumberInput,
  ScrollArea,
  SegmentedControl,
  Select,
  SimpleGrid,
  Skeleton,
  Stack,
  Switch,
  Table,
  Tabs,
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
  IconExternalLink,
  IconEye,
  IconFileDiff,
  IconGitCompare,
  IconLink,
  IconPlayerPlay,
  IconPlus,
  IconRefresh,
  IconSparkles,
} from '@tabler/icons-react';
import { useTranslation } from 'react-i18next';
import { useNavigate } from 'react-router-dom';
import { LlmPreflightHeader } from '@/components/llm/LlmPreflightHeader';
import {
  errorBadgeColor,
  extractApiError,
  formatUtcTimestamp,
  isAbortError,
  shortHash,
} from '@/components/llm/formatters';
import { ApiError } from '@/core/api/client';
import { llmApi } from '@/core/api/llmApi';
import { useProbeBusy } from '@/core/api/probeGate';
import {
  ALLOWED_PROMPT_VARS,
  type AuditLogItemOut,
  type ColdStartStatusOut,
  type GateCheckOut,
  type LLMRole,
  type PromptDiffOut,
  type PromptPreviewResponse,
  type PromptTemplateOut,
  type PromptVersionOut,
  type ProviderOut,
  type StrategyBindingOut,
  type StructuredApiErrorPayload,
} from '@/core/api/types';
import { resourceCoordinator } from '@/core/state/epochResource';
import { formatNullableMs } from '@/core/state/selectors';
import { useDelayedBusy } from '@/core/timing/useDelayedBusy';
import { useHitstop } from '@/core/timing/useHitstop';
import { useBotStore } from '@/store/botStore';
import { useLlmStore } from '@/store/llmStore';

interface PromptFormValues {
  profile: string;
  role: LLMRole;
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
  role: 'reviewer',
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
const EMPTY_TEMPLATES: PromptTemplateOut[] = [];
const EMPTY_BINDINGS: StrategyBindingOut[] = [];
const ROLES: readonly LLMRole[] = ['reviewer', 'critic'];

const ALLOWED_VAR_OPTIONS = ALLOWED_PROMPT_VARS.map((v) => ({ value: v, label: v }));

interface ParsedStructuredError {
  code: string | null;
  message: string;
  gates: GateCheckOut[];
}

function parseStructuredError(
  err: unknown,
  t: (key: string, opts?: Record<string, unknown>) => string,
): ParsedStructuredError {
  if (err instanceof ApiError) {
    const payload = err.payload as StructuredApiErrorPayload | undefined;
    const code = typeof payload?.code === 'string' && payload.code ? payload.code : null;
    const gates = Array.isArray(payload?.gates) ? payload.gates : [];
    if (code) {
      const translated = t(`errors.${code}`, { defaultValue: '' });
      if (translated) {
        return { code, message: translated, gates };
      }
    }
    return {
      code,
      message: payload?.message || err.detail || t('common.unknownError'),
      gates,
    };
  }
  return {
    code: null,
    message: extractApiError(err, t('common.unknownError')),
    gates: [],
  };
}

function resolveCertificateBadge(
  certStatus: string | undefined,
  t: (key: string) => string,
): { color: string; label: string } {
  switch (certStatus) {
    case 'passed':
      return { color: 'green', label: t('bindings.certPassed') };
    case 'legacy_migrated':
      return { color: 'yellow', label: t('bindings.certLegacyMigrated') };
    case 'cold_start_override':
      return { color: 'yellow', label: t('bindings.certPendingReeval') };
    case 'dry_run':
      return { color: 'blue', label: t('bindings.certDryRun') };
    case 'failed':
      return { color: 'red', label: t('bindings.certFailed') };
    case 'missing':
    default:
      return { color: 'gray', label: t('bindings.certMissing') };
  }
}

export function LlmPromptsPage() {
  const { t } = useTranslation('llm');
  const navigate = useNavigate();
  const activeBotId = useBotStore((s) => s.activeBotId);
  const runtime = useBotStore((s) => (activeBotId ? s.runtimeByBot[activeBotId] : undefined));

  const botLlm = useLlmStore((s) => (activeBotId ? s.byBot[activeBotId] : undefined));
  const prompts = botLlm?.prompts ?? EMPTY_PROMPTS;
  const providers = botLlm?.providers ?? EMPTY_PROVIDERS;
  const templates = botLlm?.templates ?? EMPTY_TEMPLATES;
  const bindings = botLlm?.bindings ?? EMPTY_BINDINGS;
  const bindingsMeta = botLlm?.bindingsMeta ?? null;
  const llmStatus = botLlm?.status ?? null;
  const selectedStrategy = botLlm?.selectedStrategy ?? null;

  const fetchPrompts = useLlmStore((s) => s.fetchPrompts);
  const fetchProviders = useLlmStore((s) => s.fetchProviders);
  const fetchTemplates = useLlmStore((s) => s.fetchTemplates);
  const fetchBindings = useLlmStore((s) => s.fetchBindings);
  const fetchStatus = useLlmStore((s) => s.fetchStatus);
  const updateBinding = useLlmStore((s) => s.updateBinding);

  const probeBusy = useProbeBusy(activeBotId);
  const [activeTab, setActiveTab] = useState<string>('versions');
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [cloningTemplateId, setCloningTemplateId] = useState<string | null>(null);

  // 2D Binding & Cold-Start Modal state
  const [bindModalOpened, setBindModalOpened] = useState(false);
  const [bindRole, setBindRole] = useState<LLMRole>('reviewer');
  const [bindPromptId, setBindPromptId] = useState<string | null>(null);
  const [bindProviderId, setBindProviderId] = useState<string | null>(null);
  const [bindEnabled, setBindEnabled] = useState(true);
  const [bindSaving, setBindSaving] = useState(false);
  const [bindError, setBindError] = useState<ParsedStructuredError | null>(null);
  const [coldStartReason, setColdStartReason] = useState('');
  const coldStartHitstop = useHitstop({ durationMs: 400 });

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
    role: LLMRole;
    system_template: string;
    user_template: string;
    required_vars: string[];
  }>({
    role: 'reviewer',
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

  const currentStrategy =
    selectedStrategy ??
    llmStatus?.active_strategy ??
    bindingsMeta?.quant_strategy ??
    runtime?.showConfig?.strategy ??
    null;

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
      await Promise.all([
        fetchPrompts(activeBotId),
        fetchProviders(activeBotId),
        fetchTemplates(activeBotId),
        fetchStatus(activeBotId),
        fetchBindings(activeBotId),
      ]);
    } catch (err) {
      if (!isAbortError(err)) {
        setError(extractApiError(err, t('common.unknownError')));
      }
    } finally {
      setLoading(false);
    }
  }, [activeBotId, fetchBindings, fetchPrompts, fetchProviders, fetchStatus, fetchTemplates, t]);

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

  const promptById = useMemo(() => {
    const map = new Map<string, PromptVersionOut>();
    for (const p of prompts) {
      map.set(p.id, p);
    }
    return map;
  }, [prompts]);

  const providerById = useMemo(() => {
    const map = new Map<string, ProviderOut>();
    for (const p of providers) {
      map.set(p.id, p);
    }
    return map;
  }, [providers]);

  const bindingByRole = useMemo(() => {
    const map = new Map<LLMRole, StrategyBindingOut>();
    for (const b of bindings) {
      if (!currentStrategy || b.quant_strategy === currentStrategy) {
        map.set(b.role, b);
      }
    }
    return map;
  }, [bindings, currentStrategy]);

  const promptSelectOptions = useMemo(
    () =>
      prompts.map((p) => ({
        value: p.id,
        label: `${p.profile}@${p.version} [${p.role}] (${shortHash(p.prompt_hash, 8)})`,
      })),
    [prompts],
  );

  const rolePromptSelectOptions = useMemo(() => {
    const matching = prompts.filter((p) => p.role === bindRole);
    const list = matching.length > 0 ? matching : prompts;
    return list.map((p) => ({
      value: p.id,
      label: `${p.profile}@${p.version} (${shortHash(p.prompt_hash, 8)})`,
    }));
  }, [prompts, bindRole]);

  const providerSelectOptions = useMemo(
    () =>
      providers.map((p) => ({
        value: p.id,
        label: `${p.name} — ${p.model}`,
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

  const activeColdStartStatus: ColdStartStatusOut | null = useMemo(() => {
    const roleBinding = bindingByRole.get(bindRole);
    return roleBinding?.cold_start_status ?? bindingsMeta?.cold_start_status ?? null;
  }, [bindingByRole, bindRole, bindingsMeta?.cold_start_status]);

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
      role: prompt.role ?? 'reviewer',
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
    const primary = prompt?.id ?? prompts[0]?.id ?? null;
    const secondary = prompts.find((p) => p.id !== primary)?.id ?? primary;
    setDiffFromId(primary);
    setDiffAgainstId(secondary);
    setDiffOpened(true);
  };

  const handleOpenPreview = (draft: {
    role: LLMRole;
    system_template: string;
    user_template: string;
    required_vars: string[];
  }) => {
    setPreviewDraft(draft);
    setPreviewResult(null);
    setPreviewError(null);
    setPreviewOpened(true);
  };

  const openBindModal = (role: LLMRole, preselectedPrompt?: PromptVersionOut) => {
    coldStartHitstop.cancel();
    const existing = bindingByRole.get(role);
    setBindRole(role);
    setBindPromptId(
      preselectedPrompt?.id ??
        existing?.prompt_version_id ??
        prompts.find((p) => p.role === role)?.id ??
        prompts[0]?.id ??
        null,
    );
    setBindProviderId(existing?.provider_id ?? providers[0]?.id ?? null);
    setBindEnabled(existing ? existing.enabled : true);
    setBindError(null);
    setColdStartReason('');
    setBindModalOpened(true);
  };

  const submitBinding = async (opts?: {
    coldStartAction?: 'import_dryrun' | 'override';
    auditReason?: string;
  }) => {
    if (!activeBotId || !currentStrategy || !bindPromptId || !bindProviderId) {
      return;
    }
    setBindSaving(true);
    setBindError(null);
    try {
      await updateBinding(activeBotId, currentStrategy, bindRole, {
        prompt_version_id: bindPromptId,
        provider_id: bindProviderId,
        enabled: bindEnabled,
        cold_start_action: opts?.coldStartAction ?? null,
        audit_reason: opts?.auditReason,
      });
      notifications.show({
        color: 'teal',
        message: t('bindings.bindSuccess', {
          strategy: currentStrategy,
          role: t(`roles.${bindRole}`),
        }),
      });
      setBindModalOpened(false);
    } catch (err) {
      const parsed = parseStructuredError(err, t);
      setBindError(parsed);
      notifications.show({
        color: 'red',
        title: t('bindings.bindFailed'),
        message: parsed.message,
      });
    } finally {
      setBindSaving(false);
    }
  };

  const handleCloneTemplate = async (tpl: PromptTemplateOut) => {
    if (!activeBotId) {
      return;
    }
    setCloningTemplateId(tpl.template_id);
    try {
      await llmApi.createPrompt(activeBotId, {
        profile: tpl.profile,
        role: tpl.role,
        source_template_id: tpl.template_id,
        system_template: tpl.system_template,
        user_template: tpl.user_template,
        required_vars: tpl.required_vars,
        temperature: tpl.temperature,
        max_tokens: tpl.max_tokens,
        allow_thinking: tpl.allow_thinking,
        output_schema_version: tpl.output_schema_version,
      });
      notifications.show({
        color: 'teal',
        message: t('templates.cloneSuccess', { templateId: tpl.template_id }),
      });
      await fetchPrompts(activeBotId);
      setActiveTab('versions');
    } catch (err) {
      notifications.show({
        color: 'red',
        message: parseStructuredError(err, t).message,
      });
    } finally {
      setCloningTemplateId(null);
    }
  };

  const handleCreatePrompt = form.onSubmit(async (values) => {
    if (!activeBotId) {
      return;
    }
    setSaving(true);
    try {
      const created = await llmApi.createPrompt(activeBotId, {
        profile: values.profile.trim(),
        role: values.role,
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
        message: parseStructuredError(err, t).message,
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
        role: previewDraft.role,
        required_vars: previewDraft.required_vars,
        source_trace_id: sourceTraceId.trim() || null,
        run_real_ai: runRealAi,
        provider_id: previewProviderId || null,
      });
      setPreviewResult(res);
    } catch (err) {
      if (!isAbortError(err)) {
        setPreviewError(parseStructuredError(err, t).message);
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
      <LlmPreflightHeader />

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

      <Tabs
        value={activeTab}
        onChange={(v) => setActiveTab(v ?? 'versions')}
        data-testid="prompts-tabs"
      >
        <Tabs.List>
          <Tabs.Tab value="versions" data-testid="prompts-tab-versions">
            {t('templates.tabVersions')} ({prompts.length})
          </Tabs.Tab>
          <Tabs.Tab value="templates" data-testid="prompts-tab-templates">
            {t('templates.tabTemplates')} ({templates.length})
          </Tabs.Tab>
        </Tabs.List>

        <Tabs.Panel value="versions" pt="md">
          <Stack gap="md" miw={0}>
            {/* 2D Strategy Bindings Card */}
            <Card withBorder radius="md" p="sm" data-testid="strategy-bindings-card">
              <Stack gap="xs" miw={0}>
                <Group justify="space-between" wrap="wrap" gap="xs">
                  <Group gap="xs" wrap="wrap">
                    <Title order={5}>{t('bindings.title')}</Title>
                    {currentStrategy ? (
                      <Badge size="sm" variant="outline" color="blue" ff="monospace">
                        {currentStrategy}
                      </Badge>
                    ) : null}
                    {bindingsMeta?.heterogeneity_status ? (
                      <Badge
                        size="xs"
                        variant="light"
                        color={
                          bindingsMeta.heterogeneity_status === 'heterogeneous'
                            ? 'green'
                            : bindingsMeta.heterogeneity_status === 'blocked'
                              ? 'red'
                              : bindingsMeta.heterogeneity_status === 'same_model_diff_prompt'
                                ? 'yellow'
                                : 'gray'
                        }
                      >
                        {t(`preflight.heterogeneity.${bindingsMeta.heterogeneity_status}`, {
                          defaultValue: bindingsMeta.heterogeneity_status,
                        })}
                      </Badge>
                    ) : null}
                  </Group>
                </Group>

                {!currentStrategy ? (
                  <Text size="xs" c="dimmed">
                    {t('bindings.selectStrategyHint')}
                  </Text>
                ) : (
                  <Table.ScrollContainer minWidth={640}>
                    <Table verticalSpacing="xs" highlightOnHover>
                      <Table.Thead>
                        <Table.Tr>
                          <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('bindings.roleCol')}</Table.Th>
                          <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('bindings.promptCol')}</Table.Th>
                          <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('bindings.providerCol')}</Table.Th>
                          <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('bindings.certCol')}</Table.Th>
                          <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('bindings.actionsCol')}</Table.Th>
                        </Table.Tr>
                      </Table.Thead>
                      <Table.Tbody>
                        {ROLES.map((role) => {
                          const binding = bindingByRole.get(role);
                          const prompt = binding ? promptById.get(binding.prompt_version_id) : undefined;
                          const provider = binding ? providerById.get(binding.provider_id) : undefined;
                          const cert = resolveCertificateBadge(binding?.certificate_status, t);

                          return (
                            <Table.Tr key={role} data-testid={`binding-row-${role}`}>
                              <Table.Td>
                                <Badge
                                  size="xs"
                                  variant="light"
                                  color={role === 'reviewer' ? 'blue' : 'violet'}
                                  style={{ flexShrink: 0, whiteSpace: 'nowrap' }}
                                >
                                  {t(`roles.${role}`)}
                                </Badge>
                              </Table.Td>
                              <Table.Td>
                                {binding ? (
                                  <Text size="xs" fw={600} ff="monospace">
                                    {prompt
                                      ? `${prompt.profile}@${prompt.version}`
                                      : shortHash(binding.prompt_version_id, 10)}
                                  </Text>
                                ) : (
                                  <Text size="xs" c="dimmed">
                                    —
                                  </Text>
                                )}
                              </Table.Td>
                              <Table.Td>
                                {binding ? (
                                  <Text size="xs" ff="monospace">
                                    {provider ? `${provider.name} (${provider.model})` : binding.provider_id}
                                  </Text>
                                ) : (
                                  <Text size="xs" c="dimmed">
                                    —
                                  </Text>
                                )}
                              </Table.Td>
                              <Table.Td>
                                {binding ? (
                                  <Badge
                                    size="xs"
                                    color={cert.color}
                                    variant={
                                      binding.certificate_status === 'legacy_migrated' ||
                                      binding.certificate_status === 'cold_start_override'
                                        ? 'filled'
                                        : 'light'
                                    }
                                    style={{ flexShrink: 0, whiteSpace: 'nowrap' }}
                                    data-testid={`binding-cert-${role}`}
                                  >
                                    {cert.label}
                                  </Badge>
                                ) : (
                                  <Text size="xs" c="dimmed">
                                    —
                                  </Text>
                                )}
                              </Table.Td>
                              <Table.Td>
                                <Button
                                  size="compact-xs"
                                  variant="light"
                                  color="teal"
                                  leftSection={<IconLink size={12} />}
                                  onClick={() => openBindModal(role)}
                                  data-testid={`bind-role-${role}`}
                                >
                                  {t('bindings.bindButton')}
                                </Button>
                              </Table.Td>
                            </Table.Tr>
                          );
                        })}
                      </Table.Tbody>
                    </Table>
                  </Table.ScrollContainer>
                )}
              </Stack>
            </Card>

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
                      <Table.ScrollContainer minWidth={340}>
                        <Table striped highlightOnHover verticalSpacing="xs">
                          <Table.Thead>
                            <Table.Tr>
                              <Table.Th style={{ whiteSpace: 'nowrap' }}>
                                {t('prompts.columns.version')}
                              </Table.Th>
                              <Table.Th style={{ whiteSpace: 'nowrap' }}>
                                {t('prompts.columns.role')}
                              </Table.Th>
                              <Table.Th style={{ whiteSpace: 'nowrap' }}>
                                {t('prompts.columns.hash')}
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
                                    <Text size="xs" fw={600} truncate="end">
                                      {prompt.profile}@{prompt.version}
                                    </Text>
                                  </Tooltip>
                                </Table.Td>
                                <Table.Td>
                                  <Badge
                                    size="xs"
                                    variant="light"
                                    color={prompt.role === 'critic' ? 'violet' : 'blue'}
                                    style={{ flexShrink: 0, whiteSpace: 'nowrap' }}
                                  >
                                    {t(`roles.${prompt.role ?? 'reviewer'}`, {
                                      defaultValue: prompt.role ?? 'reviewer',
                                    })}
                                  </Badge>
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
                                  <Group gap={4} wrap="nowrap">
                                    {currentStrategy ? (
                                      <Tooltip label={t('bindings.bindButton')}>
                                        <ActionIcon
                                          size="sm"
                                          variant="light"
                                          color="teal"
                                          aria-label={t('bindings.bindButton')}
                                          onClick={() => openBindModal(prompt.role ?? 'reviewer', prompt)}
                                          data-testid={`bind-prompt-${prompt.id}`}
                                        >
                                          <IconLink size={14} />
                                        </ActionIcon>
                                      </Tooltip>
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
                                            role: prompt.role ?? 'reviewer',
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

                      <SimpleGrid cols={{ base: 1, sm: 3 }} spacing="sm">
                        <TextInput
                          label={t('prompts.form.profileLabel')}
                          placeholder={t('prompts.form.profilePlaceholder')}
                          required
                          {...form.getInputProps('profile')}
                        />
                        <Select
                          label={t('prompts.form.roleLabel')}
                          allowDeselect={false}
                          data={ROLES.map((r) => ({ value: r, label: t(`roles.${r}`) }))}
                          data-testid="prompt-role-select"
                          {...form.getInputProps('role')}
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
                              role: form.values.role,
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
          </Stack>
        </Tabs.Panel>

        <Tabs.Panel value="templates" pt="md" data-testid="starter-templates-panel">
          {templates.length === 0 ? (
            <Card withBorder radius="md" p="md">
              <Text size="sm" c="dimmed" ta="center">
                {t('templates.empty')}
              </Text>
            </Card>
          ) : (
            <SimpleGrid cols={{ base: 1, md: 2 }} spacing="md">
              {templates.map((tpl) => {
                const localizedTitle = t(`templates.items.${tpl.template_id}.title`, {
                  defaultValue: tpl.template_id,
                });
                const localizedSummary = t(`templates.items.${tpl.template_id}.summary`, {
                  defaultValue: tpl.profile,
                });

                return (
                  <Card
                    key={tpl.template_id}
                    withBorder
                    radius="md"
                    p="md"
                    data-testid={`starter-template-${tpl.template_id}`}
                  >
                    <Stack gap="sm" miw={0}>
                      <Group justify="space-between" align="flex-start" wrap="nowrap" gap="xs">
                        <Stack gap={2} miw={0}>
                          <Text size="sm" fw={700}>
                            {localizedTitle}
                          </Text>
                          <Text size="xs" c="dimmed">
                            {localizedSummary}
                          </Text>
                        </Stack>
                        <Button
                          size="xs"
                          variant="light"
                          color="teal"
                          loading={cloningTemplateId === tpl.template_id}
                          onClick={() => void handleCloneTemplate(tpl)}
                          data-testid={`clone-template-${tpl.template_id}`}
                        >
                          {t('templates.cloneButton')}
                        </Button>
                      </Group>

                      <Group gap={6} wrap="wrap">
                        <Badge size="xs" variant="outline" color="gray">
                          {t('templates.readOnlyBadge')}
                        </Badge>
                        <Badge
                          size="xs"
                          variant="light"
                          color={tpl.role === 'critic' ? 'violet' : 'blue'}
                        >
                          {t(`roles.${tpl.role}`, { defaultValue: tpl.role })}
                        </Badge>
                        <Badge size="xs" variant="outline" ff="monospace">
                          {t('templates.schemaLabel')}: {tpl.output_schema_version}
                        </Badge>
                        <Badge size="xs" variant="light" color="gray" ff="monospace">
                          T={tpl.temperature}
                        </Badge>
                        <Badge size="xs" variant="light" color="gray" ff="monospace">
                          {tpl.max_tokens} tok
                        </Badge>
                      </Group>

                      <Group gap={4} wrap="wrap">
                        <Text size="xs" c="dimmed">
                          {t('templates.requiredVarsLabel')}:
                        </Text>
                        {tpl.required_vars.map((v) => (
                          <Code key={v}>{v}</Code>
                        ))}
                      </Group>
                    </Stack>
                  </Card>
                );
              })}
            </SimpleGrid>
          )}
        </Tabs.Panel>
      </Tabs>

      {/* 2D Binding & Cold-Start Path A / Path B Modal */}
      <Modal
        opened={bindModalOpened}
        onClose={() => {
          coldStartHitstop.cancel();
          setBindModalOpened(false);
        }}
        size="lg"
        title={t('bindings.bindModalTitle', {
          strategy: currentStrategy ?? '',
          role: t(`roles.${bindRole}`),
        })}
        data-testid="binding-modal"
      >
        <Stack gap="sm">
          <Select
            label={t('bindings.promptCol')}
            data={rolePromptSelectOptions}
            value={bindPromptId}
            onChange={setBindPromptId}
            searchable
            required
            data-testid="binding-prompt-select"
          />

          <Select
            label={t('bindings.providerCol')}
            data={providerSelectOptions}
            value={bindProviderId}
            onChange={setBindProviderId}
            searchable
            required
            data-testid="binding-provider-select"
          />

          <Switch
            label={t('bindings.enabledLabel')}
            checked={bindEnabled}
            onChange={(e) => setBindEnabled(e.currentTarget.checked)}
            data-testid="binding-enabled-switch"
          />

          {bindError ? (
            <Alert
              color="red"
              variant="light"
              icon={<IconAlertTriangle size={16} />}
              title={bindError.code ?? t('bindings.bindFailed')}
              data-testid="binding-error-alert"
            >
              <Stack gap="xs">
                <Text size="xs">{bindError.message}</Text>
                {bindError.gates.length > 0 ? (
                  <Table verticalSpacing={4}>
                    <Table.Thead>
                      <Table.Tr>
                        <Table.Th>{t('eval.twoLedger.gateColCode')}</Table.Th>
                        <Table.Th>{t('eval.twoLedger.gateColActual')}</Table.Th>
                        <Table.Th>{t('eval.twoLedger.gateColThreshold')}</Table.Th>
                        <Table.Th>{t('eval.twoLedger.gateColVerdict')}</Table.Th>
                      </Table.Tr>
                    </Table.Thead>
                    <Table.Tbody>
                      {bindError.gates.map((g) => (
                        <Table.Tr key={g.code}>
                          <Table.Td ff="monospace">{g.code}</Table.Td>
                          <Table.Td ff="monospace">{String(g.actual ?? '—')}</Table.Td>
                          <Table.Td ff="monospace">{String(g.threshold ?? '—')}</Table.Td>
                          <Table.Td>
                            <Badge size="xs" color={g.verdict === 'PASS' ? 'green' : 'red'}>
                              {g.verdict}
                            </Badge>
                          </Table.Td>
                        </Table.Tr>
                      ))}
                    </Table.Tbody>
                  </Table>
                ) : null}
              </Stack>
            </Alert>
          ) : null}

          <Group justify="flex-end" gap="xs">
            <Button
              variant="default"
              size="xs"
              onClick={() => {
                coldStartHitstop.cancel();
                setBindModalOpened(false);
              }}
            >
              {t('common.cancel')}
            </Button>
            <Button
              size="xs"
              loading={bindSaving}
              disabled={!bindPromptId || !bindProviderId}
              onClick={() => void submitBinding()}
              data-testid="save-binding-btn"
            >
              {t('bindings.saveBinding')}
            </Button>
          </Group>

          {activeColdStartStatus ? (
            <>
              <Divider />
              <Stack gap="xs" data-testid="cold-start-section">
                <Group justify="space-between" wrap="wrap">
                  <Text size="sm" fw={700}>
                    {t('bindings.coldStart.title')}
                  </Text>
                  <Badge size="xs" variant="outline" ff="monospace">
                    {t('bindings.coldStart.liveSamplesCount', {
                      count: activeColdStartStatus.live_scored_samples,
                    })}
                  </Badge>
                </Group>

                <SimpleGrid cols={{ base: 1, sm: 2 }} spacing="sm">
                  {/* Path A: Reuse Dry-Run */}
                  <Card withBorder radius="sm" p="sm" data-testid="cold-start-path-a">
                    <Stack gap="xs">
                      <Text size="xs" fw={700}>
                        {t('bindings.coldStart.pathATitle')}
                      </Text>
                      <Text size="xs" c="dimmed">
                        {activeColdStartStatus.path_a_dryrun_available
                          ? t('bindings.coldStart.pathAAvailable', {
                              samples: activeColdStartStatus.path_a_dryrun_samples,
                            })
                          : t('bindings.coldStart.pathAUnavailable')}
                      </Text>
                      {activeColdStartStatus.path_a_dryrun_available ? (
                        <Text size="xs" c={activeColdStartStatus.path_a_has_matching_cert ? 'teal' : 'dimmed'}>
                          {activeColdStartStatus.path_a_has_matching_cert
                            ? t('bindings.coldStart.pathAMatchingCert')
                            : t('bindings.coldStart.pathANoCert')}
                        </Text>
                      ) : null}

                      {activeColdStartStatus.path_a_has_matching_cert ? (
                        <Button
                          size="xs"
                          variant="light"
                          color="teal"
                          loading={bindSaving}
                          disabled={!bindPromptId || !bindProviderId}
                          onClick={() => void submitBinding({ coldStartAction: 'import_dryrun' })}
                          data-testid="cold-start-import-btn"
                        >
                          {t('bindings.coldStart.pathAAction')}
                        </Button>
                      ) : null}

                      <Button
                        size="xs"
                        variant="default"
                        rightSection={<IconExternalLink size={12} />}
                        disabled={!activeColdStartStatus.path_a_dryrun_available}
                        onClick={() => {
                          const params = new URLSearchParams({
                            snapshot_source: 'dry_run',
                            role: bindRole,
                          });
                          if (currentStrategy) {
                            params.set('strategy', currentStrategy);
                          }
                          setBindModalOpened(false);
                          navigate(`/llm/eval?${params.toString()}`);
                        }}
                        data-testid="cold-start-eval-dryrun-link"
                      >
                        {t('bindings.coldStart.runDryRunEval')}
                      </Button>
                    </Stack>
                  </Card>

                  {/* Path B: One-Time Override */}
                  <Card withBorder radius="sm" p="sm" data-testid="cold-start-path-b">
                    <Stack gap="xs">
                      <Text size="xs" fw={700}>
                        {t('bindings.coldStart.pathBTitle')}
                      </Text>
                      <Text size="xs" c="dimmed">
                        {activeColdStartStatus.path_b_eligible
                          ? t('bindings.coldStart.pathBEligible')
                          : t('bindings.coldStart.pathBExhausted')}
                      </Text>
                      {activeColdStartStatus.path_b_eligible ? (
                        <>
                          <Textarea
                            size="xs"
                            minRows={2}
                            required
                            label={t('bindings.coldStart.auditReasonLabel')}
                            placeholder={t('bindings.coldStart.auditReasonPlaceholder')}
                            value={coldStartReason}
                            onChange={(e) => setColdStartReason(e.currentTarget.value)}
                            data-testid="cold-start-audit-reason"
                          />
                          <Button
                            size="xs"
                            color={coldStartHitstop.isArmed ? 'orange' : 'yellow'}
                            variant={coldStartHitstop.isArmed ? 'filled' : 'light'}
                            loading={bindSaving || coldStartHitstop.isExecuting}
                            disabled={
                              !bindPromptId ||
                              !bindProviderId ||
                              coldStartReason.trim().length === 0
                            }
                            onClick={() =>
                              coldStartHitstop.trigger(() =>
                                submitBinding({
                                  coldStartAction: 'override',
                                  auditReason: coldStartReason.trim(),
                                }),
                              )
                            }
                            data-testid="cold-start-override-btn"
                          >
                            {coldStartHitstop.isArmed
                              ? t('bindings.coldStart.pathBArmedAbort')
                              : t('bindings.coldStart.pathBAction')}
                          </Button>
                        </>
                      ) : null}
                    </Stack>
                  </Card>
                </SimpleGrid>
              </Stack>
            </>
          ) : null}
        </Stack>
      </Modal>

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

          <Group gap="sm" align="flex-end" wrap="wrap">
            <Stack gap={4}>
              <Text size="xs" fw={500}>
                {t('prompts.preview.roleLabel')}
              </Text>
              <SegmentedControl
                size="xs"
                value={previewDraft.role}
                onChange={(v) =>
                  setPreviewDraft((d) => ({ ...d, role: v === 'critic' ? 'critic' : 'reviewer' }))
                }
                data={ROLES.map((r) => ({ value: r, label: t(`roles.${r}`) }))}
                data-testid="preview-role-control"
              />
            </Stack>
            <Select
              style={{ flex: 1, minWidth: 200 }}
              label={t('prompts.preview.providerLabel')}
              placeholder={t('prompts.preview.providerPlaceholder')}
              data={providerSelectOptions}
              value={previewProviderId}
              onChange={setPreviewProviderId}
              clearable
            />
          </Group>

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
